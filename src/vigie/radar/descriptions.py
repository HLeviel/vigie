"""Descriptions complètes **fournies** par l'utilisateur (spec ``radar`` 1.8, section 6 bis).

Les sources ne donnent souvent qu'un extrait. ``radar`` ne va jamais chercher la page d'origine :
il **lit** un fichier ``offres/<clé>.md`` que l'utilisateur dépose lui-même dans le stockage privé
(S3, ou un dossier local avec ``--descriptions``). Le contenu est une entrée **non fiable**.

Jamais d'``uid``, de titre ni de contenu dans les journaux : compteurs seulement.
"""

import hashlib
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from botocore.exceptions import BotoCoreError, ClientError

from vigie.match.store import ScoreStore
from vigie.radar.models import SourceReport
from vigie.radar.normalize import html_to_text, normalize_spaces, strip_invisible
from vigie.radar.state import S3State
from vigie.radar.store import Store

logger = logging.getLogger(__name__)

PREFIX = "offres/"
MAX_PROVIDED_BYTES = 100 * 1024
MIN_PROVIDED_CHARS = 300
DESCRIPTIONS_SOURCE = "descriptions"  # nom de la ligne de ``run_sources``

_UNSAFE_KEY_CHARS = re.compile(r"[^A-Za-z0-9._-]")
_ABSENT = {"NoSuchKey", "404", "NotFound"}
_NOT_MODIFIED = {"304", "NotModified"}


class DescriptionReadError(Exception):
    """Lecture impossible d'une description fournie. Comptée, jamais affichée (le message est fixe
    et reste hors de la liste des exceptions affichables, spec radar section 7)."""


def offer_file_key(uid: str) -> str:
    """Nom (sans extension) du fichier d'une offre : ``:`` devient ``_``, le reste hors de
    ``[A-Za-z0-9._-]`` devient ``-``."""
    return _UNSAFE_KEY_CHARS.sub("-", uid.replace(":", "_"))


def offer_file_name(uid: str) -> str:
    return f"{offer_file_key(uid)}.md"


@dataclass(frozen=True)
class Fetched:
    data: bytes
    etag: str | None


FetchResult = Fetched | Literal["absent", "unchanged"]


class DescriptionSource(Protocol):
    def fetch(self, key: str, etag: str | None) -> FetchResult:
        """Lit ``<clé>.md``. ``etag`` : version déjà chargée (lecture conditionnelle)."""
        ...


class S3Descriptions:
    """``GetObject`` conditionnel sur ``offres/<clé>.md`` du bucket de l'état."""

    def __init__(self, state: S3State) -> None:
        self._state = state

    def fetch(self, key: str, etag: str | None) -> FetchResult:
        options: dict[str, Any] = {"IfNoneMatch": etag} if etag else {}
        try:
            response = self._state.client().get_object(
                Bucket=self._state.bucket, Key=f"{PREFIX}{key}.md", **options
            )
            data = response["Body"].read(MAX_PROVIDED_BYTES + 1)
            new_etag = response.get("ETag")
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in _ABSENT:
                return "absent"
            if code in _NOT_MODIFIED:
                return "unchanged"
            raise DescriptionReadError("lecture d'une description fournie impossible") from None
        except (BotoCoreError, OSError):
            raise DescriptionReadError("lecture d'une description fournie impossible") from None
        return Fetched(bytes(data), str(new_etag) if new_etag else None)


class LocalDescriptions:
    """Dossier local (``--descriptions DIR``) : ``<clé>.md``, sans ETag."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def fetch(self, key: str, etag: str | None) -> FetchResult:
        path = self._directory / f"{key}.md"
        try:
            if not path.is_file():
                return "absent"
            with path.open("rb") as handle:
                return Fetched(handle.read(MAX_PROVIDED_BYTES + 1), None)
        except OSError:
            raise DescriptionReadError("lecture d'une description fournie impossible") from None


@dataclass
class DescriptionsReport:
    checked: int = 0  # offres interrogées
    loaded: int = 0  # nouvelle version chargée
    unchanged: int = 0  # déjà chargée (304 ou contenu identique)
    ignored: int = 0  # fichier refusé (taille, UTF-8, trop court)
    errors: int = 0  # lecture impossible (hors absent et inchangé)
    rescored: int = 0  # offres dont les scores ont été effacés

    def as_source_report(self) -> SourceReport:
        """Ligne ``descriptions`` : vérifiées, chargées, inchangées, ignorées, erreurs."""
        return SourceReport(
            source=DESCRIPTIONS_SOURCE,
            fetched=self.checked,
            new=self.loaded,
            duplicates=self.unchanged,
            filtered=self.ignored,
            errors=self.errors,
        )


def describe(report: DescriptionsReport) -> str:
    return (
        f"{DESCRIPTIONS_SOURCE} : vérifiées={report.checked} chargées={report.loaded} "
        f"inchangées={report.unchanged} ignorées={report.ignored} erreurs={report.errors}"
    )


def clean_provided(data: bytes) -> str | None:
    """Texte d'une description fournie, ou ``None`` si elle est refusée.

    UTF-8 strict, 100 Ko au plus, HTML retiré par la fonction des sources, au moins 300
    caractères une fois nettoyé. Les caractères invisibles sont **conservés** dans le texte
    stocké, comme pour les sources : ils servent à la détection ``suspicious`` (``match`` et le
    digest les retirent à chaque usage).
    """
    if len(data) > MAX_PROVIDED_BYTES:
        return None
    try:
        raw = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    text = html_to_text(raw)
    if len(normalize_spaces(strip_invisible(text))) < MIN_PROVIDED_CHARS:
        return None
    return text


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_provided_descriptions(
    store: Store,
    source: DescriptionSource | None,
    *,
    only: Iterable[str] | None = None,
    now: datetime | None = None,
) -> DescriptionsReport | None:
    """Charge les descriptions fournies des offres en attente, ou seulement celles de ``only``
    (`cv` : l'offre demandée, notifiée ou non).

    ``None`` si aucune source de descriptions n'est configurée. Une description qui change efface
    les scores de ``match`` de l'offre si elle n'est pas notifiée (elle sera rescorée). Une erreur
    de lecture est comptée, sans arrêter l'exécution.
    """
    if source is None:
        return None
    moment = now or datetime.now(UTC)
    report = DescriptionsReport()
    scores = ScoreStore(store)
    uids = list(dict.fromkeys(store.pending_uids() if only is None else only))
    known = store.existing_uids(uids)
    uids = [uid for uid in uids if uid in known]
    for uid in uids:
        report.checked += 1
        try:
            result = source.fetch(offer_file_key(uid), store.provided_etag(uid))
        except DescriptionReadError:
            report.errors += 1
            continue
        if result == "absent":
            continue
        if result == "unchanged":
            report.unchanged += 1
            continue
        text = clean_provided(result.data)
        if text is None:
            report.ignored += 1
            continue
        digest = text_digest(text)
        if digest == store.provided_hash(uid):
            report.unchanged += 1
            store.set_provided_description(uid, text, digest, result.etag, moment)
            continue
        store.set_provided_description(uid, text, digest, result.etag, moment)
        report.loaded += 1
        if not store.is_notified(uid):
            scores.delete_for(uid)
            report.rescored += 1
    store.commit()
    if report.errors:
        logger.warning(
            "Descriptions fournies : %d lecture(s) impossible(s), ces offres gardent leur extrait.",
            report.errors,
        )
    return report
