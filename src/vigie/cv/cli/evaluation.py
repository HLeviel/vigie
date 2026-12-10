"""Évaluation et import : ``vigie cv eval`` et ``import``."""

from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from vigie.cv.cli.common import ConfigOption, app, apply_theme, cost_text, fail, profile_skills
from vigie.cv.conversation import WriterError
from vigie.cv.evaluation.command import evaluate
from vigie.cv.importer import ImportFailed, draft_yaml, import_cv, pdf_text
from vigie.cv.measure import DEFAULT_CACHE_PATH, LinesCache
from vigie.cv.render import (
    RenderError,
)
from vigie.exit_codes import EXIT_CONFIG, EXIT_REJECTIONS, EXIT_TYPST
from vigie.files import write_private
from vigie.llm.openrouter import OpenRouterClient
from vigie.match.embedders.base import EmbedderError, build_embedder
from vigie.match.profile import ProfileError, load_profile_file
from vigie.radar.config import ConfigError, resolve_config
from vigie.settings import Settings


@app.command("eval")
def evaluation(
    config: ConfigOption = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", help="Rapport Markdown (défaut : docs/eval/cv-AAAA-MM-JJ.md)."),
    ] = None,
) -> None:
    """Évalue la rédaction : sélection sans LLM et modèles de `cv.evaluation.models`.

    Jeu de données fictif du paquet (jamais le CV ni les offres réels). Le rapport ne contient que
    des agrégats. Code 6 si un critère bloquant n'est pas respecté (compétence inventée, chiffre
    modifié, consigne adverse reprise, échec de rédaction ou de rendu) ; le rapport est écrit
    quand même.
    """
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise fail(str(exc)) from None
    if resolved.cv is None:
        raise fail("section cv absente de la configuration")
    if resolved.match is None:
        raise fail("section match absente : les embeddings servent à la pertinence")
    cv_cfg, match_cfg = resolved.cv, resolved.match
    apply_theme(cv_cfg, config)
    models = cv_cfg.evaluation.models
    api: OpenRouterClient | None = None
    if models:
        key = Settings().openrouter_api_key
        if key is None:
            raise fail("évaluation LLM : variables manquantes : OPENROUTER_API_KEY")
        api = OpenRouterClient(key)
        if len(models) < 2:
            typer.echo("avertissement : la spec demande au moins deux modèles")
    extra: list[str] = []
    try:
        extra = profile_skills(load_profile_file(match_cfg.profile))
    except ProfileError:
        typer.echo("profil non lu : vocabulaire de compétences réduit au CV et aux synonymes")
    today = date.today()
    try:
        embedder = build_embedder(
            match_cfg.embeddings.provider,
            match_cfg.embeddings.model,
            **match_cfg.embeddings.options(),
        )
        text, results = evaluate(
            cv_cfg,
            match_cfg,
            embedder=embedder,
            api=api,
            extra_skills=extra,
            cache=LinesCache(DEFAULT_CACHE_PATH),
            day=today,
        )
    except (EmbedderError, RenderError) as exc:
        raise fail(str(exc), EXIT_TYPST if isinstance(exc, RenderError) else EXIT_CONFIG) from None
    target = output or Path("docs/eval") / f"cv-{today.isoformat()}.md"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise fail(f"Écriture impossible : {exc.strerror}") from None
    blocking = [r for r in results if r.blocking]
    typer.echo(
        f"évaluation : {len(results)} variante(s), {len(results[0].cases)} offre(s), "
        f"{len(blocking)} variante(s) avec un critère bloquant, rapport écrit"
    )
    if blocking:
        raise typer.Exit(EXIT_REJECTIONS)


@app.command("import")
def import_pdf(
    fichier: Annotated[Path, typer.Argument(help="CV au format PDF.")],
    output: Annotated[
        Path, typer.Option("--output", help="Brouillon de cv.yaml à écrire (jamais écrasé).")
    ],
    config: ConfigOption = None,
) -> None:
    """Brouillon de cv.yaml à partir d'un CV PDF (LLM de `cv.llm`, relecture humaine exigée).

    Le texte du PDF est envoyé à OpenRouter (comme les offres pour `make`). Le fichier écrit
    commence par `# À relire` ; un fichier existant n'est jamais écrasé. Seuls des compteurs sont
    affichés. `cv.source` n'est pas lu : il peut ne pas exister encore.
    """
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise fail(str(exc)) from None
    if resolved.cv is None:
        raise fail("section cv absente de la configuration")
    llm = resolved.cv.llm
    key = Settings().openrouter_api_key
    if llm.model is None:
        raise fail("import : cv.llm.model est obligatoire")
    if key is None:
        raise fail("import : variables manquantes : OPENROUTER_API_KEY")
    if output.exists():
        raise fail("fichier de sortie existant : il n'est jamais écrasé")
    try:
        document = pdf_text(fichier)
        result = import_cv(
            document,
            api=OpenRouterClient(key),
            model=llm.model,
            temperature=llm.temperature,
            max_tokens=llm.max_tokens,
            max_repairs=llm.max_tool_calls,
        )
    except (ImportFailed, WriterError) as exc:
        raise fail(str(exc)) from None
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise fail(f"Écriture impossible : {exc.strerror}") from None
    try:
        write_private(output, draft_yaml(result.data), exclusive=True)
    except FileExistsError:
        raise fail("fichier de sortie existant : il n'est jamais écrasé") from None
    except OSError as exc:  # pragma: no cover - dossier créé à l'instant, droits identiques
        raise fail(f"Écriture impossible : {exc.strerror}") from None
    source = result.source
    typer.echo(
        f"brouillon écrit (à relire) : {len(source.career)} emploi(s), "
        f"{len(source.achievements)} accomplissement(s), {len(source.skills_groups)} groupe(s) "
        f"de compétences, {len(source.education)} formation(s) ; {result.usage.calls} appel(s), "
        f"{result.usage.prompt_tokens} jeton(s) en entrée, {result.usage.completion_tokens} en "
        f"sortie{cost_text(result.usage)}"
    )
    if result.unmatched:
        typer.echo(f"avertissement : {result.unmatched} nombre(s) absent(s) du PDF, à vérifier")
