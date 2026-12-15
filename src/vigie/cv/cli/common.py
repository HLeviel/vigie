"""Éléments communs aux commandes ``vigie cv`` : application, options, échec, configuration."""

from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from vigie.career.source import (
    CvSource,
    CvSourceError,
    load_cv_file,
)
from vigie.cv.config import CvConfig
from vigie.cv.measure import DEFAULT_CACHE_PATH, LinesCache, Measures, measure
from vigie.cv.pipeline import Prepared, prepare
from vigie.cv.relevance import RelevanceError
from vigie.cv.render import (
    Language,
    RenderError,
)
from vigie.cv.theme import ThemeError, check_template_folder, configure
from vigie.exit_codes import EXIT_CONFIG
from vigie.llm.decisions import DecisionsClient
from vigie.llm.openrouter import Usage
from vigie.match.config import MatchConfig
from vigie.match.embedders.base import Embedder, EmbedderError, build_embedder
from vigie.match.profile import Profile, ProfileError
from vigie.radar.config import DEFAULT_CONFIG_PATH, ConfigError, RadarConfig, resolve_config
from vigie.radar.database import description_source
from vigie.radar.descriptions import describe, load_provided_descriptions
from vigie.radar.store import Store
from vigie.settings import Settings

app = typer.Typer(help="cv : CV adapté et lettre de motivation.", no_args_is_help=True)


ConfigOption = Annotated[
    Path | None, typer.Option("--config", help="Fichier de configuration YAML.")
]


DbOption = Annotated[Path | None, typer.Option("--db", help="Chemin de radar.db.")]


class Lang(StrEnum):
    FR = "fr"
    EN = "en"


LangOption = Annotated[
    Lang | None, typer.Option("--lang", help="Langue du CV (défaut : cv.language, sinon fr).")
]


LetterOption = Annotated[
    bool | None,
    typer.Option("--letter/--no-letter", help="Lettre (défaut : `cv.letter.enabled`)."),
]


DEFAULT_OUTPUT = Path("out/cv")


def fail(message: str, code: int = EXIT_CONFIG) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(code)


LLM_CHECK_IGNORED = "contrôle LLM optionnel non implémenté, option ignorée"


def warn_llm_check(cv_cfg: CvConfig) -> None:
    """``cv.verify.llm_check`` n'a pas d'effet (spec cv 7, issue à-vérifier) : le dire, sans
    faire croire à un contrôle qui n'a pas lieu."""
    if cv_cfg.verify.llm_check:
        typer.echo(LLM_CHECK_IGNORED, err=True)


def apply_theme(cv_cfg: CvConfig, config: Path | None) -> None:
    """Thème et polices de la configuration ; une police introuvable est une erreur, sans repli.

    Le dossier d'un gabarit complet ne doit contenir ni la configuration ni ``cv.source`` : Typst y
    lit tout fichier (racine).
    """
    protected = {"le fichier de configuration": config or DEFAULT_CONFIG_PATH}
    protected["cv.source"] = cv_cfg.source
    try:
        check_template_folder(cv_cfg.template, "cv.template", protected)
        check_template_folder(cv_cfg.letter_template, "cv.letter_template", protected)
        configure(cv_cfg.theme, cv_cfg.fonts_dir, cv_cfg.template, cv_cfg.letter_template)
    except ThemeError as exc:
        raise fail(str(exc)) from None


def target_languages(cv_language: str, requested: Lang | None) -> list[Language]:
    if requested is not None:
        return [requested.value]
    return ["fr", "en"] if cv_language == "auto" else [cv_language]  # type: ignore[list-item]


def profile_skills(profile: Profile) -> list[str]:
    skills = profile.skills
    return [*skills.must_have, *skills.nice_to_have, *skills.avoid]


def cv_setup(config: Path | None) -> tuple[RadarConfig, CvConfig, MatchConfig, CvSource]:
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise fail(str(exc)) from None
    if resolved.cv is None:
        raise fail("section cv absente de la configuration")
    if resolved.match is None:
        raise fail("section match absente : les embeddings servent à la pertinence")
    apply_theme(resolved.cv, config)
    try:
        return resolved, resolved.cv, resolved.match, load_cv_file(resolved.cv.source)
    except CvSourceError as exc:
        raise fail(str(exc)) from None


def relevance_clients(
    cv_cfg: CvConfig, match_cfg: MatchConfig, *, evaluation: bool = False
) -> tuple[Embedder | None, DecisionsClient | None]:
    """Seuls les fournisseurs utilisés sont construits : les embeddings de ``match`` (variante),
    le client Decisions (clé ``OPENROUTER_API_KEY``). Avec ``evaluation``, aussi ceux des variantes
    de ``cv.evaluation.relevance``."""
    configs = [cv_cfg.relevance, *(cv_cfg.evaluation.relevance if evaluation else [])]
    embedder = None
    if any(c.provider == "embeddings" for c in configs):
        embedder = build_embedder(
            match_cfg.embeddings.provider,
            match_cfg.embeddings.model,
            **match_cfg.embeddings.options(),
        )
    decisions = None
    if any(c.provider == "jev" for c in configs):
        key = Settings().openrouter_api_key
        if key is None:
            raise fail("pertinence : variables manquantes : OPENROUTER_API_KEY")
        decisions = DecisionsClient(key)
    return embedder, decisions


def prepare_offer(
    uid: str, cv_cfg: CvConfig, match_cfg: MatchConfig, source: CvSource, store: Store
) -> Prepared:
    found = store.offers_by_uid([uid])
    if not found:
        raise fail("offre introuvable dans la base")
    # Description fournie : chargée pour cette offre seulement ; l'état S3 n'est pas réécrit (spec
    # cv section 13), le chargement vaut donc pour l'exécution.
    loaded = load_provided_descriptions(store, description_source(), only=[uid])
    if loaded is not None:
        typer.echo(describe(loaded), err=True)
        found = store.offers_by_uid([uid])
    try:
        embedder, decisions = relevance_clients(cv_cfg, match_cfg)
        return prepare(
            cv=source,
            cv_cfg=cv_cfg,
            match_cfg=match_cfg,
            store=store,
            offer=found[0],
            embedder=embedder,
            decisions=decisions,
            cache=LinesCache(DEFAULT_CACHE_PATH),
        )
    except (EmbedderError, ProfileError, RenderError, RelevanceError) as exc:
        raise fail(str(exc)) from None


def load_source(config: Path | None) -> tuple[CvSource, str]:
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise fail(str(exc)) from None
    if resolved.cv is None:
        raise fail("section cv absente de la configuration")
    apply_theme(resolved.cv, config)
    try:
        return load_cv_file(resolved.cv.source), resolved.cv.language
    except CvSourceError as exc:
        raise fail(str(exc)) from None


def measure_source(source: CvSource, language: Language) -> Measures:
    try:
        return measure(source, language, LinesCache(DEFAULT_CACHE_PATH))
    except RenderError as exc:
        raise fail(str(exc)) from None


def cost_text(usage: Usage) -> str:
    """Coût estimé : seulement s'il est donné par le serveur (sinon non renseigné)."""
    return f", coût estimé {usage.cost:.4f} crédit(s)" if usage.cost is not None else ""
