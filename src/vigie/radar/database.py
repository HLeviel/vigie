"""Accès à la base ``radar.db`` pour les commandes ``match`` et ``cv`` (lecture ou écriture).

Base locale, ou état S3 si ``VIGIE_STATE_BUCKET`` est défini : l'état est alors téléchargé d'abord
et, en écriture, renvoyé après une commande réussie (écriture conditionnelle, comme ``radar run``).
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import typer

from vigie.exit_codes import EXIT_CONFIG, EXIT_STATE
from vigie.radar.descriptions import DescriptionSource, S3Descriptions
from vigie.radar.state import S3State, StateSyncError
from vigie.radar.store import DEFAULT_DB_PATH, Store, StoreError
from vigie.settings import Settings


def _fail(message: str) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(EXIT_CONFIG)


def state_for(settings: Settings) -> S3State | None:
    """L'état S3 configuré, ou ``None`` (base locale seule)."""
    return S3State(settings.vigie_state_bucket) if settings.vigie_state_bucket else None


def description_source(settings: Settings | None = None) -> DescriptionSource | None:
    """Descriptions fournies dans le bucket de l'état, ou ``None`` sans ``VIGIE_STATE_BUCKET``."""
    state = state_for(settings or Settings())
    return S3Descriptions(state) if state is not None else None


@contextmanager
def open_database(db: Path | None, *, write: bool, err: bool = False) -> Iterator[Store]:
    """Ouvre la base ; avec ``VIGIE_STATE_BUCKET``, l'état est lu depuis S3 d'abord et, si
    ``write``, réécrit après une commande réussie (écriture conditionnelle, comme ``radar run``).
    Une commande qui échoue ne renvoie rien. ``err`` : messages sur la sortie d'erreur (export vers
    la sortie standard)."""
    settings = Settings()
    path = db or settings.vigie_db_path or DEFAULT_DB_PATH
    state = state_for(settings)
    remote = None
    if state is not None:
        try:
            remote = state.pull(path)
        except StateSyncError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(EXIT_STATE) from None
        typer.echo("état S3 : " + ("téléchargé" if remote.etag else "aucun état"), err=err)
    if not path.exists():
        raise _fail("aucune base : lancer d'abord `vigie radar run`")
    try:
        store = Store.open(path)
    except StoreError as exc:
        raise _fail(str(exc)) from None
    try:
        yield store
    except BaseException:
        store.close()
        raise
    store.close()
    if state is not None and remote is not None and write:
        try:
            state.push(path, remote)
        except StateSyncError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(EXIT_STATE) from None
        typer.echo("état S3 : synchronisé", err=err)
