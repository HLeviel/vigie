"""Interface en ligne de commande : ``vigie cv check``, ``schema`` et ``verify`` (étapes 1 à 3 ; les
autres commandes suivent).

Le contrôle de la page 1 et des gabarits viendra avec le rendu (étape 4).

Comme pour ``radar`` et ``match``, la sortie n'affiche que des compteurs, des noms de variables et
des positions : jamais le contenu du CV, ni un secret.
"""

from pathlib import Path
from typing import Annotated

import typer

from vigie.cv.schema import DraftError, draft_json_schema_text, ensure_matches_cv, load_draft_file
from vigie.cv.source import CvSource, CvSourceError, compare_with_profile, load_cv_file
from vigie.cv.verify import OfferInfo, verify_draft
from vigie.match.cli import _database
from vigie.match.profile import Profile, ProfileError, load_profile_file
from vigie.radar.config import ConfigError, resolve_config
from vigie.settings import Settings

app = typer.Typer(help="cv : CV adapté et lettre de motivation.", no_args_is_help=True)

ConfigOption = Annotated[
    Path | None, typer.Option("--config", help="Fichier de configuration YAML.")
]

DbOption = Annotated[Path | None, typer.Option("--db", help="Chemin de radar.db.")]

EXIT_CONFIG = 1
EXIT_REJECTIONS = 6  # au moins un rejet du vérificateur (comme le code 6 de `radar run`)


def _fail(message: str) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(EXIT_CONFIG)


@app.command()
def check(config: ConfigOption = None) -> None:
    """Vérifie ``cv.yaml``, sa cohérence avec ``profile.yaml`` et les secrets, sans réseau."""
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    cv_cfg = resolved.cv
    if cv_cfg is None:
        raise _fail("section cv absente de la configuration")
    typer.echo("configuration cv valide" + ("" if cv_cfg.enabled else " (désactivée)"))
    try:
        source = load_cv_file(cv_cfg.source)
    except CvSourceError as exc:
        raise _fail(str(exc)) from None
    typer.echo(
        f"CV de référence valide : {len(source.summary)} phrase(s) d'accroche, "
        f"{len(source.career)} emploi(s), {len(source.achievements)} accomplissement(s), "
        f"{len(source.skills_groups)} groupe(s) de compétences, {len(source.education)} "
        f"formation(s), {len(source.certifications)} certification(s), "
        f"{len(source.languages)} langue(s)"
    )
    typer.echo(f"empreinte du CV : {source.cv_hash[:12]}")
    _check_profile_consistency(resolved.match.profile if resolved.match else None, source)
    if cv_cfg.llm.enabled:
        missing = Settings().missing(["cv_llm"])
        if missing:
            raise _fail("rédaction LLM : variables manquantes : " + ", ".join(missing))
        typer.echo("rédaction LLM : activée (OpenRouter), secrets : présents")
    else:
        typer.echo("rédaction LLM : désactivée")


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
def schema(
    output: Annotated[
        Path | None, typer.Option("--output", help="Fichier de sortie (défaut : sortie standard).")
    ] = None,
) -> None:
    """Exporte le schéma JSON du brouillon (utile à la Skill et au LLM)."""
    text = draft_json_schema_text()
    if output is None:
        typer.echo(text, nl=False)
        return
    try:
        output.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise _fail(f"Écriture impossible : {exc.strerror}") from None
    typer.echo(f"schéma du brouillon écrit : {len(text.splitlines())} ligne(s)")


def _profile_skills(profile: Profile) -> list[str]:
    skills = profile.skills
    return [*skills.must_have, *skills.nice_to_have, *skills.avoid]


@app.command()
def verify(
    brouillon: Annotated[Path, typer.Argument(help="Brouillon JSON à vérifier.")],
    config: ConfigOption = None,
    db: DbOption = None,
) -> None:
    """Vérifie un brouillon (garde-fou) : code 6 si au moins un rejet, 1 si invalide.

    La base n'est lue que si le brouillon contient une lettre (noms propres de l'offre).
    """
    try:
        resolved = resolve_config(config)
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    cv_cfg = resolved.cv
    if cv_cfg is None:
        raise _fail("section cv absente de la configuration")
    try:
        source = load_cv_file(cv_cfg.source)
        draft = load_draft_file(brouillon)
        ensure_matches_cv(draft, source.cv_hash)
    except (CvSourceError, DraftError) as exc:
        raise _fail(str(exc)) from None

    offer: OfferInfo | None = None
    if draft.letter:
        with _database(db, write=False) as store:
            found = store.offers_by_uid([draft.offer_uid])
        if not found:
            raise _fail("offre du brouillon introuvable dans la base")
        item = found[0]
        offer = OfferInfo(item.title, item.company, item.location_label)

    extra: list[str] = []
    if resolved.match is not None:
        try:
            extra = _profile_skills(load_profile_file(resolved.match.profile))
        except ProfileError:
            typer.echo("profil non lu : vocabulaire de compétences réduit au CV et aux synonymes")
    rejections = verify_draft(
        draft,
        source,
        offer=offer,
        key_max=cv_cfg.key_max,
        letter_max_words=cv_cfg.letter.max_words,
        extra_skills=extra,
    )
    typer.echo(f"brouillon lu : {len(rejections)} rejet(s)")
    # Chemin, contrôle et élément en cause (un chiffre, une compétence, un identifiant) :
    # jamais la phrase. À lire en local ou dans vigie-run, comme `context` et `make`.
    for rejection in rejections:
        typer.echo(f"  {rejection.path} | {rejection.control} | {rejection.element}")
    if rejections:
        raise typer.Exit(EXIT_REJECTIONS)
