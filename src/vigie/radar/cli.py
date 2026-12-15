"""Interface en ligne de commande : ``vigie radar run | check | stats | digest``.

Les sorties n'affichent que des compteurs et des noms de variables, jamais de secret, d'intitulé
d'offre ni de critère de recherche. Le digest, lui, contient les offres : il va dans un fichier
(créé en mode 0600), pas sur la sortie standard sauf demande explicite (``--output -``).
"""

import json
import logging
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer

from vigie.cv.cli import app as cv_app
from vigie.errors import failure_reason
from vigie.exit_codes import (
    EXIT_ALL_FAILED,
    EXIT_CONFIG,
    EXIT_DELIVERY,
    EXIT_MATCH,
    EXIT_OK,
    EXIT_SOME_FAILED,
    EXIT_STATE,
)
from vigie.files import write_private
from vigie.match.cli import app as match_app
from vigie.match.console import describe_match
from vigie.match.profile import ProfileError
from vigie.match.runner import MatchReport, key_for, run_match
from vigie.match.store import ScoringKey
from vigie.radar.config import ConfigError, RadarConfig, resolve_config
from vigie.radar.database import open_database
from vigie.radar.descriptions import (
    DescriptionSource,
    LocalDescriptions,
    S3Descriptions,
    describe,
    load_provided_descriptions,
    offer_file_key,
)
from vigie.radar.digest import SCORING_UNAVAILABLE, build_digest, render
from vigie.radar.models import SourceReport
from vigie.radar.notify import DigestSender, NotifyError, SmtpSender
from vigie.radar.pipeline import (
    SourcePlan,
    UnknownSourceSelectionError,
    plan_sources,
    run_pipeline,
)
from vigie.radar.sources.ats import SUPPORTED_PLATFORMS
from vigie.radar.state import RemoteState, S3State, StateSyncError
from vigie.radar.store import DEFAULT_DB_PATH, Store, StoreError
from vigie.settings import REQUIRED_BY_FEATURE, Settings

root = typer.Typer(
    name="vigie", help="Vigie : copilote de recherche d'emploi.", no_args_is_help=True
)
app = typer.Typer(help="radar : veille quotidienne des offres.", no_args_is_help=True)
root.add_typer(app, name="radar")
root.add_typer(match_app, name="match")
root.add_typer(cv_app, name="cv")

ConfigOption = Annotated[
    Path | None, typer.Option("--config", help="Fichier de configuration YAML.")
]
DbOption = Annotated[Path | None, typer.Option("--db", help="Chemin de radar.db.")]
DescriptionsOption = Annotated[
    Path | None,
    typer.Option(
        "--descriptions",
        help="Dossier des descriptions fournies (`<clé>.md`), sans VIGIE_STATE_BUCKET.",
    ),
]
EmailOption = Annotated[
    bool,
    typer.Option(
        "--email/--no-email", help="Envoie le digest par email si les variables SMTP existent."
    ),
]


def _settings() -> Settings:
    return Settings()


def _sender(settings: Settings) -> DigestSender:
    return SmtpSender(settings)


def _state(settings: Settings) -> S3State | None:
    return S3State(settings.vigie_state_bucket) if settings.vigie_state_bucket else None


def _fail(message: str) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(EXIT_CONFIG)


def _load(config_path: Path | None) -> RadarConfig:
    try:
        return resolve_config(config_path)
    except ConfigError as exc:
        raise _fail(str(exc)) from None


def _scoring_key(cfg: RadarConfig) -> tuple[ScoringKey | None, str | None]:
    """Clé de scoring du digest, ou un message si le profil est illisible (digest par date)."""
    if cfg.match is None or not cfg.match.enabled:
        return None, None
    try:
        return key_for(cfg.match), None
    except ProfileError:
        return None, "Scoring indisponible (profil illisible) : offres triées par date."


def _db_path(db: Path | None, settings: Settings) -> Path:
    return db or settings.vigie_db_path or DEFAULT_DB_PATH


def _describe_ats(cfg: RadarConfig) -> None:
    """Compteurs seulement : les entreprises ciblées sont confidentielles."""
    if not cfg.sources.ats.enabled:
        return
    if not cfg.ats_companies:
        typer.echo("source ats : aucune entreprise dans ats_companies")
        return
    unsupported = sorted(
        {c.platform for c in cfg.ats_companies if c.platform not in SUPPORTED_PLATFORMS}
    )
    count = sum(c.platform in unsupported for c in cfg.ats_companies)
    if unsupported:
        typer.echo(
            f"source ats : {count} entreprise(s) sur une plateforme non prise en charge "
            f"({', '.join(unsupported)}), ignorée(s)"
        )


def _describe_plan(plan: SourcePlan) -> None:
    for name in plan.active:
        typer.echo(f"source {name} : active")
    for name in plan.pending_access:
        typer.echo(f"source {name} : en attente d'accès (identifiants absents), ignorée")
    for name in plan.not_implemented:
        typer.echo(f"source {name} : pas encore implémentée, ignorée")


@app.command()
def check(
    config: ConfigOption = None,
    ci: Annotated[
        bool,
        typer.Option(
            "--ci", help="Exige aussi l'envoi du digest et l'état S3 (workflow planifié)."
        ),
    ] = False,
) -> None:
    """Vérifie la configuration et la présence des secrets, sans appel réseau."""
    settings = _settings()
    cfg = _load(config)
    typer.echo(f"configuration valide : {len(cfg.searches)} recherche(s)")
    try:
        plan = plan_sources(cfg, settings)
    except UnknownSourceSelectionError as exc:  # pragma: no cover (sans --source)
        raise _fail(str(exc)) from None
    _describe_plan(plan)
    _describe_ats(cfg)
    if plan.missing_variables:
        raise _fail("variables d'environnement manquantes : " + ", ".join(plan.missing_variables))
    email_missing = settings.missing(["email"])
    total = len(REQUIRED_BY_FEATURE["email"])
    if ci and email_missing or 0 < len(email_missing) < total:
        raise _fail("envoi du digest : variables manquantes : " + ", ".join(email_missing))
    typer.echo(
        "envoi du digest : configuré" if not email_missing else "envoi du digest : non configuré"
    )
    state_missing = settings.missing(["state_s3"])
    if ci and state_missing:
        raise _fail("état S3 : variables manquantes : " + ", ".join(state_missing))
    typer.echo("état : S3" if not state_missing else "état : fichier local seulement")
    typer.echo("secrets : présents")


def _description_source(state: S3State | None, directory: Path | None) -> DescriptionSource | None:
    """Descriptions fournies : le bucket de l'état s'il existe, sinon ``--descriptions DIR``."""
    if state is not None:
        return S3Descriptions(state)
    return LocalDescriptions(directory) if directory is not None else None


def _plan(cfg: RadarConfig, settings: Settings, source: str | None) -> SourcePlan:
    try:
        plan = plan_sources(cfg, settings, only=source)
    except UnknownSourceSelectionError as exc:
        raise _fail(str(exc)) from None
    _describe_plan(plan)
    if plan.missing_variables:
        raise _fail("variables d'environnement manquantes : " + ", ".join(plan.missing_variables))
    return plan


def _email_setup(settings: Settings, send_email: bool, dry_run: bool) -> tuple[bool, bool]:
    """(envoi possible, variables SMTP absentes) ; une configuration partielle est une erreur."""
    email_missing = settings.missing(["email"])
    email_total = len(REQUIRED_BY_FEATURE["email"])
    if send_email and not dry_run and 0 < len(email_missing) < email_total:
        raise _fail("envoi du digest : variables manquantes : " + ", ".join(email_missing))
    return send_email and not email_missing, bool(email_missing)


@contextmanager
def _workdir(path: Path, state: S3State | None, dry_run: bool) -> Iterator[Path]:
    """Chemin de la base ; en ``--dry-run`` avec S3, un dossier jetable : rien n'est conservé."""
    scratch: tempfile.TemporaryDirectory[str] | None = None
    if dry_run and state:
        scratch = tempfile.TemporaryDirectory()
        path = Path(scratch.name) / "radar.db"
    try:
        yield path
    finally:
        if scratch is not None:
            scratch.cleanup()


def _pull_state(state: S3State | None, path: Path) -> RemoteState | None:
    if state is None:
        return None
    try:
        remote = state.pull(path)
    except StateSyncError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(EXIT_STATE) from None
    typer.echo("état S3 : " + ("téléchargé" if remote.etag else "aucun état, première exécution"))
    return remote


def _push_state(
    state: S3State | None, path: Path, remote: RemoteState | None, dry_run: bool
) -> bool:
    """Renvoie l'état ; vrai si la synchronisation a échoué."""
    if not state or remote is None or dry_run:
        return False
    try:
        state.push(path, remote)
    except StateSyncError as exc:
        typer.echo(str(exc), err=True)
        return True
    typer.echo("état S3 : synchronisé")
    return False


def _open_store(path: Path, dry_run: bool) -> Store:
    try:
        return Store.open_copy(path) if dry_run else Store.open(path)
    except StoreError as exc:
        raise _fail(str(exc)) from None


def _deliver(
    store: Store,
    cfg: RadarConfig,
    settings: Settings,
    now: datetime,
    *,
    match_failed: bool,
    llm_failed: bool,
) -> str:
    """Construit, envoie et marque le digest ; ``sent:a/b``, ``nothing`` ou ``failed:<raison>``."""
    scoring, scoring_note = _scoring_key(cfg)
    if match_failed:
        scoring, scoring_note = None, SCORING_UNAVAILABLE  # panne : tri par date
    llm_note = (
        "Étage LLM ignoré pour cette exécution : les offres restent triées par score hybride."
        if llm_failed
        else None
    )
    digest = build_digest(store, cfg.digest, now, scoring, scoring_note, llm_note)
    if not digest.should_send:
        return "nothing"
    try:
        _sender(settings).send(digest)
    except NotifyError as exc:
        return f"failed:{exc}"
    store.mark_notified([*(item.uid for item in digest.items), *digest.below_uids], now)
    return f"sent:{len(digest.items)}/{digest.total}"


def _record_descriptions(
    store: Store, run_id: str, state: S3State | None, directory: Path | None, now: datetime
) -> str | None:
    """Charge les descriptions fournies, enregistre la ligne ``descriptions`` ; la ligne console."""
    report = load_provided_descriptions(store, _description_source(state, directory), now=now)
    if report is None:
        return None
    store.merge_run_source(run_id, report.as_source_report())
    store.commit()
    return describe(report)


def _echo_sources(result_sources: list[SourceReport]) -> None:
    for report in result_sources:
        flag = " ÉCHEC" + failure_reason(report.error_message) if report.error_message else ""
        typer.echo(
            f"{report.source} : récupérées={report.fetched} nouvelles={report.new} "
            f"filtrées={report.filtered} doublons={report.duplicates} "
            f"erreurs={report.errors} ({report.duration_ms} ms){flag}"
        )


@app.command()
def run(
    config: ConfigOption = None,
    db: DbOption = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Collecte sans rien écrire en base.")
    ] = False,
    source: Annotated[str | None, typer.Option("--source", help="Une seule source.")] = None,
    since: Annotated[
        datetime | None,
        typer.Option("--since", formats=["%Y-%m-%d"], help="Date de début (AAAA-MM-JJ)."),
    ] = None,
    send_email: EmailOption = True,
    descriptions: DescriptionsOption = None,
) -> None:
    """Collecte, charge les descriptions fournies, score (match), envoie le digest, synchronise."""
    settings = _settings()
    cfg = _load(config)
    plan = _plan(cfg, settings, source)
    can_send, not_configured = _email_setup(settings, send_email, dry_run)

    state = _state(settings)
    with _workdir(_db_path(db, settings), state, dry_run) as path:
        remote = _pull_state(state, path)
        store = _open_store(path, dry_run)
        since_utc = since.replace(tzinfo=UTC) if since else None
        now = datetime.now(UTC)
        with store:
            result = run_pipeline(cfg, settings, store, plan, since=since_utc)
            run_id = result.report.run_id
            descriptions_line = _record_descriptions(store, run_id, state, descriptions, now)
            match_report: MatchReport | None = None
            if cfg.match is not None and cfg.match.enabled:
                match_report = run_match(cfg.match, store, run_id=run_id)
                store.add_run_source(run_id, match_report.as_source_report())
                for extra_row in (
                    match_report.embeddings_source_report(),
                    match_report.llm_source_report(),
                ):
                    if extra_row is not None:
                        store.add_run_source(run_id, extra_row)
                store.commit()
            delivery = "disabled"
            if not dry_run and can_send:
                delivery = _deliver(
                    store,
                    cfg,
                    settings,
                    now,
                    match_failed=match_report is not None and match_report.failed,
                    llm_failed=match_report is not None and match_report.llm_failed,
                )
            pending = store.count_pending()
        state_failed = _push_state(state, path, remote, dry_run)

    _echo_sources(result.report.sources)
    if descriptions_line:
        typer.echo(descriptions_line)
    if match_report is not None:
        typer.echo(describe_match(match_report))
    typer.echo(f"offres à notifier : {pending}")
    typer.echo(_describe_delivery(delivery, dry_run, send_email, not_configured))
    if dry_run:
        typer.echo("dry-run : rien n'a été écrit, aucun email envoyé")
    code = result.exit_code
    if match_report is not None and match_report.any_failure:
        code = EXIT_MATCH
    if delivery.startswith("failed"):
        code = EXIT_DELIVERY
    if state_failed:
        code = EXIT_STATE
    raise typer.Exit(code)


@app.command()
def collect(
    config: ConfigOption = None,
    db: DbOption = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Collecte sans rien écrire en base.")
    ] = False,
    source: Annotated[str | None, typer.Option("--source", help="Une seule source.")] = None,
    since: Annotated[
        datetime | None,
        typer.Option("--since", formats=["%Y-%m-%d"], help="Date de début (AAAA-MM-JJ)."),
    ] = None,
) -> None:
    """Collecte, dédoublonne, filtre et stocke ; ni scoring ni digest."""
    settings = _settings()
    cfg = _load(config)
    plan = _plan(cfg, settings, source)
    state = _state(settings)
    with _workdir(_db_path(db, settings), state, dry_run) as path:
        remote = _pull_state(state, path)
        store = _open_store(path, dry_run)
        since_utc = since.replace(tzinfo=UTC) if since else None
        with store:
            result = run_pipeline(cfg, settings, store, plan, since=since_utc)
        state_failed = _push_state(state, path, remote, dry_run)
    _echo_sources(result.report.sources)
    typer.echo(f"offres à notifier : {result.pending}")
    if dry_run:
        typer.echo("dry-run : rien n'a été écrit")
    raise typer.Exit(EXIT_STATE if state_failed else result.exit_code)


_RUN_STATUS_CODES = {"failed": EXIT_ALL_FAILED, "partial": EXIT_SOME_FAILED}


@app.command()
def notify(
    config: ConfigOption = None,
    db: DbOption = None,
    send_email: EmailOption = True,
    descriptions: DescriptionsOption = None,
) -> None:
    """Charge les descriptions fournies, envoie le digest et marque les offres ; sans collecte."""
    settings = _settings()
    cfg = _load(config)
    can_send, not_configured = _email_setup(settings, send_email, False)
    state = _state(settings)
    path = _db_path(db, settings)
    remote = _pull_state(state, path)
    if not path.exists():
        raise _fail("aucune base : lancer d'abord `vigie radar collect`")
    store = _open_store(path, False)
    now = datetime.now(UTC)
    with store:
        runs = store.recent_runs(1)
        last = runs[0] if runs else None
        rows = {str(r["source"]): r for r in last["sources"]} if last else {}
        match_failed = bool(rows.get("match", {}).get("error_message"))
        llm_failed = bool(rows.get("match:llm", {}).get("error_message"))
        descriptions_line = (
            _record_descriptions(store, str(last["run_id"]), state, descriptions, now)
            if last
            else describe_loaded(store, state, descriptions, now)
        )
        delivery = "disabled"
        if can_send:
            delivery = _deliver(
                store, cfg, settings, now, match_failed=match_failed, llm_failed=llm_failed
            )
        pending = store.count_pending()
    state_failed = _push_state(state, path, remote, False)

    if descriptions_line:
        typer.echo(descriptions_line)
    typer.echo(f"offres à notifier : {pending}")
    typer.echo(_describe_delivery(delivery, False, send_email, not_configured))
    code = _RUN_STATUS_CODES.get(str(last["status"]) if last else "", EXIT_OK)
    if match_failed or llm_failed:
        code = EXIT_MATCH
    if delivery.startswith("failed"):
        code = EXIT_DELIVERY
    if state_failed:
        code = EXIT_STATE
    raise typer.Exit(code)


def describe_loaded(
    store: Store, state: S3State | None, directory: Path | None, now: datetime
) -> str | None:
    """Chargement sans exécution enregistrée : pas de ligne de rapport, seulement la console."""
    report = load_provided_descriptions(store, _description_source(state, directory), now=now)
    return describe(report) if report is not None else None


@app.command()
def export(
    config: ConfigOption = None,
    db: DbOption = None,
    run_: Annotated[
        str, typer.Option("--run", help="`last` ou l'identifiant d'une exécution.")
    ] = "last",
    all_: Annotated[
        bool,
        typer.Option("--all", help="Aussi les offres qui ont déjà une description complète."),
    ] = False,
    output: Annotated[
        str, typer.Option("--output", help="Fichier JSON Lines (0600) ; `-` pour la sortie.")
    ] = "",
) -> None:
    """Offres nouvelles d'une exécution, en JSON Lines : uid, source, url, key, description.

    Sans titre, entreprise ni description. `--config` est accepté par cohérence, non utilisé.
    """
    del config
    if not output:
        raise _fail("--output est obligatoire (fichier, ou `-` pour la sortie standard)")
    to_stdout = output == "-"
    with open_database(db, write=False, err=to_stdout) as store:
        rows = store.new_offers_of_run(run_, include_complete=all_)
    if rows is None:
        raise _fail("exécution inconnue ou aucune exécution enregistrée")
    lines = [
        json.dumps(
            {
                "uid": uid,
                "source": source,
                "url": url,
                "key": offer_file_key(uid),
                "has_full_description": complete,
            },
            ensure_ascii=False,
        )
        for uid, source, url, complete in rows
    ]
    text = "".join(f"{line}\n" for line in lines)
    if to_stdout:
        typer.echo(text, nl=False)
    else:
        write_private(Path(output), text)
    typer.echo(f"export : {len(lines)} offre(s)", err=to_stdout)


def _describe_delivery(delivery: str, dry_run: bool, send_email: bool, not_configured: bool) -> str:
    if dry_run:
        return "digest : non envoyé (dry-run)"
    if not send_email:
        return "digest : envoi désactivé (--no-email)"
    if not_configured:
        return "digest : envoi non configuré (variables SMTP absentes)"
    if delivery.startswith("failed"):
        reason = delivery.partition(":")[2]
        suffix = f" ({reason})" if reason else ""
        return f"digest : échec de l'envoi{suffix}, les offres restent à notifier"
    if delivery == "nothing":
        return "digest : aucune nouvelle offre et aucune source en échec, rien à envoyer"
    shown, _, total = delivery.removeprefix("sent:").partition("/")
    return f"digest : envoyé ({shown} offre(s) affichée(s) sur {total} à notifier)"


@app.command()
def stats(
    db: DbOption = None,
    limit: Annotated[int, typer.Option("--limit", min=1, help="Nombre d'exécutions.")] = 5,
) -> None:
    """Derniers runs et compteurs par source."""
    settings = _settings()
    path = _db_path(db, settings)
    if not path.exists():
        typer.echo("aucune base : lancer d'abord `vigie radar run`")
        return
    with Store.open(path) as store:
        runs = store.recent_runs(limit)
        pending = store.count_pending()
    if not runs:
        typer.echo("aucune exécution enregistrée")
    for run_info in runs:
        typer.echo(f"{run_info['started_at']} : {run_info['status']}")
        for src in run_info["sources"]:
            flag = " ÉCHEC" + failure_reason(src["error_message"]) if src["error_message"] else ""
            typer.echo(
                f"  {src['source']} : récupérées={src['fetched']} nouvelles={src['new']} "
                f"filtrées={src['filtered']} doublons={src['duplicates']} "
                f"erreurs={src['errors']}{flag}"
            )
    typer.echo(f"offres à notifier : {pending}")


@app.command()
def digest(
    config: ConfigOption = None,
    db: DbOption = None,
    output: Annotated[
        str | None,
        typer.Option("--output", help="Fichier de sortie ; `-` pour la sortie standard."),
    ] = None,
    mark_notified: Annotated[
        bool,
        typer.Option(
            "--mark-notified", help="Marque les offres affichées comme notifiées après l'écriture."
        ),
    ] = False,
    descriptions: DescriptionsOption = None,
) -> None:
    """Génère le digest des nouveautés depuis la base, sans collecter."""
    settings = _settings()
    cfg = _load(config)
    path = _db_path(db, settings)
    if not path.exists():
        raise _fail("aucune base : lancer d'abord `vigie radar run`")
    now = datetime.now(UTC)
    try:
        store = Store.open(path)
    except StoreError as exc:
        raise _fail(str(exc)) from None
    with store:
        # Base locale seule : les descriptions viennent du dossier `--descriptions`, jamais de S3.
        load_provided_descriptions(
            store, LocalDescriptions(descriptions) if descriptions else None, now=now
        )
        scoring, scoring_note = _scoring_key(cfg)
        result = build_digest(store, cfg.digest, now, scoring, scoring_note)
        if not result.should_send:
            typer.echo("aucune nouvelle offre et aucune source en échec : rien à écrire")
            return
        content = render(result)
        target = output or f"digest.{'html' if cfg.digest.format == 'html' else 'md'}"
        if target == "-":
            typer.echo(content, nl=False)
        else:
            write_private(Path(target), content)
        if mark_notified and result.items:
            store.mark_notified([*(item.uid for item in result.items), *result.below_uids], now)
    typer.echo(
        f"digest : {len(result.items)} offre(s) affichée(s) sur {result.total} à notifier"
        + (" (alerte : une source a échoué)" if result.has_failure else ""),
        err=target == "-",
    )


@root.callback()
def _main(verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False) -> None:
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING, format="%(message)s")
