"""Contrôle et gabarits : ``vigie cv check``, ``template`` et ``schema``."""

from pathlib import Path
from typing import Annotated

import typer

from vigie.cv.cli.common import (
    ConfigOption,
    app,
    apply_theme,
    fail,
    measure_source,
    target_languages,
    warn_llm_check,
)
from vigie.cv.config import CvConfig
from vigie.cv.render import (
    Language,
    RenderError,
    page1_fits,
    template_version,
)
from vigie.cv.schema import (
    draft_json_schema_text,
)
from vigie.cv.source import (
    CvSource,
    CvSourceError,
    compare_with_profile,
    load_cv_file,
)
from vigie.cv.template import (
    TemplateError,
    check_cv_template,
    check_letter_template,
    copy_reference,
    example_cv,
)
from vigie.match.profile import ProfileError, load_profile_file
from vigie.radar.config import ConfigError, resolve_config
from vigie.settings import Settings


@app.command()
def check(config: ConfigOption = None) -> None:
    """Vérifie ``cv.yaml``, sa cohérence avec ``profile.yaml`` et les secrets, sans réseau."""
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise fail(str(exc)) from None
    cv_cfg = resolved.cv
    if cv_cfg is None:
        raise fail("section cv absente de la configuration")
    typer.echo("configuration cv valide" + ("" if cv_cfg.enabled else " (désactivée)"))
    warn_llm_check(cv_cfg)
    apply_theme(cv_cfg, config)
    try:
        source = load_cv_file(cv_cfg.source)
    except CvSourceError as exc:
        raise fail(str(exc)) from None
    typer.echo(
        f"CV de référence valide : {len(source.summary)} phrase(s) d'accroche, "
        f"{len(source.career)} emploi(s), {len(source.achievements)} accomplissement(s), "
        f"{len(source.skills_groups)} groupe(s) de compétences, {len(source.education)} "
        f"formation(s), {len(source.certifications)} certification(s), "
        f"{len(source.languages)} langue(s)"
    )
    typer.echo(f"empreinte du CV : {source.cv_hash[:12]}")
    pins = (
        len(source.pinned_achievements()),
        sum(item.pin for item in source.education),
        sum(item.pin for item in source.certifications),
    )
    if any(pins) or source.activities:
        typer.echo(
            f"épinglés : {pins[0]} accomplissement(s), {pins[1]} formation(s), "
            f"{pins[2]} certification(s) ; activités : {len(source.activities)}"
        )
    unknown = source.unknown_dates()
    if unknown:
        noun = "date non renseignée" if unknown == 1 else "dates non renseignées"
        typer.echo(f"avertissement : {unknown} {noun}")
    _check_profile_consistency(resolved.match.profile if resolved.match else None, source)
    typer.echo(f"gabarit : version {template_version()}")
    try:
        for language in target_languages(cv_cfg.language, None):
            _check_custom_templates(cv_cfg, source, language)
            if not page1_fits(source, language):
                raise fail(
                    f"page 1 ({language}) : déborde sur une deuxième page ; raccourcir l'accroche, "
                    "les descriptions d'emploi ou les compétences de cv.yaml"
                )
            typer.echo(f"page 1 ({language}) : tient sur une page")
            _check_pinned_fit(source, language)
    except RenderError as exc:
        raise fail(str(exc)) from None
    if cv_cfg.llm.enabled:
        missing = Settings().missing(["cv_llm"])
        if missing:
            raise fail("rédaction LLM : variables manquantes : " + ", ".join(missing))
        typer.echo("rédaction LLM : activée (OpenRouter), secrets : présents")
    else:
        typer.echo("rédaction LLM : désactivée")


def _check_custom_templates(cv_cfg: CvConfig, source: CvSource, language: Language) -> None:
    """Gabarit complet (niveau 2) : contrat vérifié sur le CV fictif puis sur le vrai CV.

    Un gabarit non conforme est refusé, sans repli sur le gabarit livré.
    """
    if cv_cfg.template is None and cv_cfg.letter_template is None:
        return
    try:
        fictive = example_cv()
        if cv_cfg.template is not None:
            check_cv_template(fictive, language, fictive=True)
            if not check_cv_template(source, language, fictive=False):
                typer.echo(
                    f"avertissement : texte du PDF ({language}) vide ou désordonné ; "
                    "lisibilité par les ATS à vérifier"
                )
            typer.echo(f"gabarit complet ({language}) : contrat 1, quatre modes conformes")
        if cv_cfg.letter_template is not None:
            check_letter_template(fictive, language)
            typer.echo(f"gabarit de lettre ({language}) : conforme")
    except TemplateError as exc:
        raise fail(f"gabarit refusé : {exc}") from None


def _check_pinned_fit(source: CvSource, language: Language) -> None:
    """Les épinglés, en texte source, doivent tenir seuls en page 2 (avec les activités).

    L'échec fermé ne retire jamais un épinglé : il doit donc toujours pouvoir aboutir.
    """
    pinned = source.pinned_achievements()
    if not pinned:
        return
    result = measure_source(source, language)
    if not result.budget.fits([result.heights[i] for i in pinned], 1):
        raise fail(
            f"page 2 ({language}) : les accomplissements épinglés ne tiennent pas seuls "
            "(avec les activités) ; en épingler moins ou raccourcir leur texte"
        )
    typer.echo(f"page 2 ({language}) : épinglés et activités tiennent")


def _check_profile_consistency(profile_path: Path | None, source: CvSource) -> None:
    if profile_path is None:
        typer.echo("cohérence avec profile.yaml : non vérifiée (section match absente)")
        return
    try:
        profile = load_profile_file(profile_path)
    except ProfileError as exc:
        typer.echo(f"cohérence avec profile.yaml : non vérifiée ({exc})")
        return
    divergences = compare_with_profile(source, profile)
    if not divergences:
        typer.echo("cohérence avec profile.yaml : aucune divergence")
        return
    typer.echo(f"cohérence avec profile.yaml : {len(divergences)} divergence(s)")
    for line in divergences:
        typer.echo(f"  - {line}")


@app.command()
def template(
    output: Annotated[
        Path, typer.Option("--output", help="Dossier de destination (ex. templates/).")
    ],
) -> None:
    """Copie les gabarits de référence (CV, lettre) et le rappel du contrat."""
    try:
        written = copy_reference(output)
    except (TemplateError, OSError) as exc:
        raise fail(str(exc)) from None
    typer.echo(f"{len(written)} fichier(s) écrit(s) dans {output}")


@app.command()
def schema(
    output: Annotated[
        Path | None, typer.Option("--output", help="Fichier de sortie (défaut : sortie standard).")
    ] = None,
) -> None:
    """Exporte le schéma JSON du brouillon (utile au LLM)."""
    text = draft_json_schema_text()
    if output is None:
        typer.echo(text, nl=False)
        return
    try:
        output.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise fail(f"Écriture impossible : {exc.strerror}") from None
    typer.echo(f"schéma du brouillon écrit : {len(text.splitlines())} ligne(s)")
